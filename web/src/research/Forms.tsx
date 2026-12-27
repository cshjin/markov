import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, idempotency, post } from '../api'
import { Button, Dialog, Field, Form } from '../components'
import { useAction } from '../hooks'
import { useApp } from '../context'
import { RESEARCH_KEY_PATTERN } from '../patterns'
import type { WorkspaceState } from '../types'
import type { Campaign, Pairing, Preview, Publication, ResearchRun, WorkingCopy } from './types'

export function JsonDetails({
  value,
  title = 'Exact definition and provenance',
}: {
  value: unknown
  title?: string
}) {
  return (
    <details className="research-json">
      <summary>{title}</summary>
      {/* It scrolls, so it must be reachable by keyboard. */}
      <pre role="region" aria-label={title} tabIndex={0}>
        {JSON.stringify(value, null, 2)}
      </pre>
    </details>
  )
}

export function PublicationChoices({
  publications,
  selected,
  onChange,
  label = 'Selected publications',
}: {
  publications: Publication[]
  selected: string[]
  onChange: (ids: string[]) => void
  label?: string
}) {
  return (
    <fieldset className="research-choices">
      <legend>{label}</legend>
      {publications.map((p) => (
        <label key={p.id}>
          <input
            type="checkbox"
            checked={selected.includes(p.id)}
            onChange={(e) =>
              onChange(
                e.target.checked ? [...selected, p.id] : selected.filter((id) => id !== p.id),
              )
            }
          />
          <span>
            {p.title}{' '}
            <small>
              {p.kind} · v{p.version} · {p.id.slice(0, 8)}
            </small>
          </span>
        </label>
      ))}
      {!publications.length && <p className="muted">Publish the required inputs first.</p>}
    </fieldset>
  )
}

export function DefinitionForm({
  state,
  publications,
  initial,
  onClose,
}: {
  state: WorkspaceState
  publications: Publication[]
  initial?: Publication
  onClose: () => void
}) {
  const [kind, setKind] = useState(initial?.kind ?? 'problem')
  const [title, setTitle] = useState(initial?.title ?? '')
  const [key, setKey] = useState(initial?.key ?? '')
  const [content, setContent] = useState(
    JSON.stringify(
      initial?.content ?? {
        type: 'problem',
        definition: { rate: 1, time: 1, initial: 1 },
        unit_system: 'dimensionless',
        comparison_key: 'decay-at-t1',
      },
      null,
      2,
    ),
  )
  const capabilities = useQuery({
    queryKey: ['research-capabilities'],
    queryFn: () => api<{ plugins: { environment: object }[] }>('/research/capabilities'),
  })
  function template(next: string) {
    const first = (type: string) => publications.find((p) => p.kind === type)?.id ?? ''
    const metrics = publications.filter((p) => p.kind === 'metric')
    const templates: Record<string, object> = {
      contract: {
        type: 'contract',
        plugin: 'manual-json-v1',
        description: 'Describe the agreed entry point and output contract.',
        parser: 'json-metrics-v1',
        validator: 'finite-metrics-v1',
        required_outputs: ['result.json'],
      },
      problem: {
        type: 'problem',
        definition: {},
        unit_system: 'Specify units',
        comparison_key: 'Describe the common comparison target',
      },
      candidate: {
        type: 'candidate',
        problem_id: first('problem'),
        method: 'explicit-euler',
        configuration: { steps: 100 },
      },
      metric: {
        type: 'metric',
        unit: '1',
        direction: 'minimize',
        definition: 'State the formula or implementation.',
        reference: 'Specify the reference and its version.',
        implementation: 'manual',
      },
      spec: {
        type: 'spec',
        contract_id: first('contract'),
        problem_id: first('problem'),
        candidate_id: first('candidate'),
        metric_ids: metrics.map((p) => p.id),
        checkpoint_id: state.workspace.current_checkpoint_id,
        environment: capabilities.data?.plugins[0]?.environment ?? {
          description: 'Observed runner environment',
          sha256: '',
        },
        parameters: {},
        metric_bindings: Object.fromEntries(
          metrics.flatMap((p) =>
            p.content.implementation === 'absolute-error-decay-v1'
              ? [['absolute_error', p.id]]
              : p.content.implementation === 'euler-step-count-v1'
                ? [['steps', p.id]]
                : [],
          ),
        ),
      },
    }
    setKind(next)
    setContent(JSON.stringify(templates[next], null, 2))
  }
  const save = useAction(
    () =>
      post(`/workspaces/${state.workspace.id}/research/publications`, {
        key,
        title,
        previous_id: initial?.id,
        content: JSON.parse(content),
      }),
    onClose,
    'Immutable research definition published.',
  )
  return (
    <Dialog
      title={initial ? 'Publish a new definition version' : 'Publish a research definition'}
      description="Typed JSON is validated by the server. References name exact published versions."
      onClose={onClose}
      wide
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <div className="research-form-grid">
          <Field label="Definition type">
            <select value={kind} disabled={!!initial} onChange={(e) => template(e.target.value)}>
              {['problem', 'contract', 'candidate', 'metric', 'spec'].map((k) => (
                <option key={k}>{k}</option>
              ))}
            </select>
          </Field>
          <Field label="Version family key">
            <input
              required
              pattern={RESEARCH_KEY_PATTERN}
              disabled={!!initial}
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
          </Field>
        </div>
        <Field label="Definition title">
          <input
            required
            maxLength={180}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </Field>
        <Field
          label="Definition (validated JSON)"
          hint="Problem and candidate parameters remain domain-specific. A spec freezes code, environment and metric IDs."
        >
          <textarea
            required
            rows={16}
            className="mono"
            value={content}
            onChange={(e) => setContent(e.target.value)}
          />
        </Field>
        <JsonDetails
          title="Available exact input references"
          value={publications.map((p) => ({
            id: p.id,
            kind: p.kind,
            title: p.title,
            version: p.version,
          }))}
        />
        {save.error && (
          <p className="inline-error" role="alert">
            {save.error.message}
          </p>
        )}
        <div className="dialog-actions">
          <Button variant="secondary" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={save.isPending}>
            Publish definition
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

export function ImportForm({
  state,
  publications,
  onClose,
}: {
  state: WorkspaceState
  publications: Publication[]
  onClose: () => void
}) {
  const specs = publications.filter((p) => p.kind === 'spec')
  const [specId, setSpec] = useState(specs[0]?.id ?? '')
  const [title, setTitle] = useState('Imported computation')
  const [raw, setRaw] = useState('{"metrics": {}}')
  const [status, setStatus] = useState('completed')
  const [origin, setOrigin] = useState('human_upload')
  const [reason, setReason] = useState('')
  const [requestKey] = useState(idempotency)
  const spec = specs.find((p) => p.id === specId)
  const save = useAction(
    async () => {
      const run = await post<ResearchRun>(
        `/workspaces/${state.workspace.id}/research/runs`,
        { spec_id: specId, title },
        requestKey,
      )
      await post(
        `/research/runs/${run.id}/imports`,
        {
          raw_output: raw || null,
          execution_status: status,
          origin,
          environment: spec?.content.environment,
          reason,
        },
        { 'If-Match': String(run.version) },
      )
    },
    onClose,
    'Raw output and its validity status were recorded.',
  )
  return (
    <Dialog
      title="Import an observed result"
      description="Imported output retains its actual origin. Missing or invalid metrics stay visible."
      onClose={onClose}
      wide
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <Field label="Experiment specification">
          <select required value={specId} onChange={(e) => setSpec(e.target.value)}>
            {specs.map((p) => (
              <option key={p.id} value={p.id}>
                {p.title} · v{p.version}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Run title">
          <input required value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <div className="research-form-grid">
          <Field label="Reported execution">
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              {['completed', 'failed', 'cancelled', 'unknown', 'not_observed'].map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </Field>
          <Field label="Result origin">
            <select value={origin} onChange={(e) => setOrigin(e.target.value)}>
              <option value="human_upload">Human upload</option>
              <option value="synthetic">Synthetic fixture</option>
            </select>
          </Field>
        </div>
        <Field
          label="Raw result JSON"
          hint="Use exact metric IDs as keys in metrics. Leave empty to record missing output."
        >
          <textarea rows={9} value={raw} onChange={(e) => setRaw(e.target.value)} />
        </Field>
        <JsonDetails title="Frozen spec, metric IDs and environment" value={spec?.content} />
        <Field label="Import reason and environment confirmation">
          <textarea
            required
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Describe the source and confirm that it used the frozen environment."
          />
        </Field>
        {save.error && (
          <p className="inline-error" role="alert">
            {save.error.message}
          </p>
        )}
        <div className="dialog-actions">
          <Button type="submit" disabled={!spec} loading={save.isPending}>
            Record result
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

export function CampaignForm({
  state,
  publications,
  pairings,
  onClose,
}: {
  state: WorkspaceState
  publications: Publication[]
  pairings: Pairing[]
  onClose: () => void
}) {
  const { project } = useApp()
  const available = pairings.filter(
    (p) =>
      p.status === 'active' &&
      !p.expired &&
      p.manifest.actions.some((a) => ['local_compute', 'submit_job'].includes(a)),
  )
  const [pairingId, setPairing] = useState(available[0]?.id ?? '')
  const [selected, setSelected] = useState<string[]>([])
  const [title, setTitle] = useState('')
  const [estimate, setEstimate] = useState(1)
  const [budget, setBudget] = useState(10)
  const [hours, setHours] = useState(1)
  const [profileId, setProfile] = useState('')
  const [nodes, setNodes] = useState(1)
  const [walltime, setWalltime] = useState(600)
  const pairing = available.find((p) => p.id === pairingId)
  const runner = project?.agents.flatMap((a) => a.runners).find((r) => r.id === pairing?.runner_id)
  const facility = runner?.adapter === 'slurm'
  const selectedProfile =
    runner?.facility_profiles?.find((p) => p.id === profileId) ?? runner?.facility_profiles?.[0]
  const save = useAction(
    () =>
      post(`/workspaces/${state.workspace.id}/research/campaigns`, {
        title,
        pairing_id: pairingId,
        runs: selected.map((spec_id) => ({
          spec_id,
          estimates: facility
            ? { node_hours: (nodes * walltime) / 3600 }
            : { cpu_seconds: estimate },
        })),
        budget_limits: facility ? { node_hours: budget } : { cpu_seconds: budget },
        expires_at: Math.min(Date.now() / 1000 + hours * 3600, pairing?.expires_at ?? 0),
        facility: facility
          ? {
              profile_id: selectedProfile?.id,
              nodes,
              walltime_seconds: walltime,
              tasks_per_node: 1,
              gpus_per_node: 0,
            }
          : null,
      }),
    onClose,
    'Finite campaign proposed. Its execution owner can review the exact plan.',
  )
  return (
    <Dialog
      title="Plan a finite experiment campaign"
      description="The plan records exact inputs and resource estimates before owner approval."
      onClose={onClose}
      wide
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <Field label="Campaign title">
          <input required value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field label="Authorized execution pairing">
          <select required value={pairingId} onChange={(e) => setPairing(e.target.value)}>
            {available.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label} · {p.online ? 'online' : 'offline; will queue'}
              </option>
            ))}
          </select>
        </Field>
        {!available.length && (
          <p className="muted">
            Connect and authorize a science or facility runner in Connections first.
          </p>
        )}
        <PublicationChoices
          publications={publications.filter((p) => p.kind === 'spec')}
          selected={selected}
          onChange={setSelected}
          label="Frozen experiment specifications"
        />
        {facility ? (
          <>
            <Field label="Reviewed facility profile">
              <select
                value={selectedProfile?.id ?? ''}
                onChange={(e) => setProfile(e.target.value)}
              >
                {runner?.facility_profiles?.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} · {p.account}
                  </option>
                ))}
              </select>
            </Field>
            <div className="research-form-grid">
              <Field label="CPU nodes">
                <input
                  type="number"
                  min={1}
                  max={selectedProfile?.max_nodes ?? 1}
                  value={nodes}
                  onChange={(e) => setNodes(+e.target.value)}
                />
              </Field>
              <Field label="Walltime seconds">
                <input
                  type="number"
                  min={60}
                  max={selectedProfile?.max_walltime_seconds ?? 1800}
                  value={walltime}
                  onChange={(e) => setWalltime(+e.target.value)}
                />
              </Field>
            </div>
          </>
        ) : (
          <Field label="Estimated CPU seconds per run">
            <input
              required
              type="number"
              min={0.001}
              step="any"
              value={estimate}
              onChange={(e) => setEstimate(+e.target.value)}
            />
          </Field>
        )}
        <div className="research-form-grid">
          <Field label={facility ? 'Campaign node-hours limit' : 'Campaign CPU-seconds limit'}>
            <input
              required
              type="number"
              min={0.001}
              step="any"
              value={budget}
              onChange={(e) => setBudget(+e.target.value)}
            />
          </Field>
          <Field label="Plan expires in hours">
            <input
              required
              type="number"
              min={0.01}
              max={720}
              step="any"
              value={hours}
              onChange={(e) => setHours(+e.target.value)}
            />
          </Field>
        </div>
        {save.error && (
          <p className="inline-error" role="alert">
            {save.error.message}
          </p>
        )}
        <div className="dialog-actions">
          <Button type="submit" disabled={!pairing || !selected.length} loading={save.isPending}>
            Propose campaign
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

export function FigureForm({
  state,
  publications,
  onClose,
}: {
  state: WorkspaceState
  publications: Publication[]
  onClose: () => void
}) {
  const metrics = publications.filter((p) => p.kind === 'metric')
  const [title, setTitle] = useState('')
  const [key, setKey] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [x, setX] = useState(metrics[0]?.id ?? '')
  const [y, setY] = useState(metrics[1]?.id ?? metrics[0]?.id ?? '')
  const [chart, setChart] = useState('scatter')
  const [log, setLog] = useState(false)
  const [include, setInclude] = useState(false)
  const [preview, setPreview] = useState<Preview>()
  const data = {
    key,
    title,
    result_ids: selected,
    chart,
    x_metric_id: x,
    y_metric_id: y,
    y_scale: log ? 'log' : 'linear',
    include_unreviewed: include,
  }
  const route = `/workspaces/${state.workspace.id}/research/figures`
  const prepare = useAction(() => post<Preview>(route + '/preview', data), setPreview)
  const publish = useAction(
    () => post(route, { ...data, manifest_sha256: preview!.manifest_sha256 }),
    onClose,
    'Figure version published with exact data and exclusions.',
  )
  return (
    <Dialog
      title="Create a versioned comparison"
      description="A figure reads existing results. Personal view changes never start a simulation."
      onClose={onClose}
      wide
    >
      {preview ? (
        <>
          <JsonDetails value={preview.manifest} title="Preview dataset, units and exclusions" />
          <p className="mono research-hash">{preview.manifest_sha256}</p>
          <div className="dialog-actions">
            <Button variant="secondary" onClick={() => setPreview(undefined)}>
              Edit figure
            </Button>
            <Button loading={publish.isPending} onClick={() => publish.mutate()}>
              Publish figure version
            </Button>
          </div>
        </>
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            prepare.mutate()
          }}
        >
          <div className="research-form-grid">
            <Field label="Figure title">
              <input required value={title} onChange={(e) => setTitle(e.target.value)} />
            </Field>
            <Field label="Figure key">
              <input
                required
                pattern={RESEARCH_KEY_PATTERN}
                value={key}
                onChange={(e) => setKey(e.target.value)}
              />
            </Field>
          </div>
          <PublicationChoices
            publications={publications.filter((p) => p.kind === 'result')}
            selected={selected}
            onChange={setSelected}
            label="Exact result versions"
          />
          <div className="research-form-grid">
            <Field label="X metric">
              <select required value={x} onChange={(e) => setX(e.target.value)}>
                {metrics.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.title} [{String(m.content.unit)}]
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Y metric">
              <select required value={y} onChange={(e) => setY(e.target.value)}>
                {metrics.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.title} [{String(m.content.unit)}]
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <Field label="Chart type">
            <select value={chart} onChange={(e) => setChart(e.target.value)}>
              <option value="scatter">Scatter / resource–error trade-off</option>
              <option value="line">Line comparison by method</option>
            </select>
          </Field>
          <label className="research-check">
            <input type="checkbox" checked={log} onChange={(e) => setLog(e.target.checked)} />{' '}
            Logarithmic Y axis; report nonpositive values as excluded
          </label>
          <label className="research-check">
            <input
              type="checkbox"
              checked={include}
              onChange={(e) => setInclude(e.target.checked)}
            />{' '}
            Include validity-unconfirmed results with explicit origin labels
          </label>
          {prepare.error && (
            <p className="inline-error" role="alert">
              {prepare.error.message}
            </p>
          )}
          <div className="dialog-actions">
            <Button
              type="submit"
              disabled={!selected.length || !x || !y}
              loading={prepare.isPending}
            >
              Preview comparison
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}

export function DecisionForm({
  state,
  publications,
  onClose,
}: {
  state: WorkspaceState
  publications: Publication[]
  onClose: () => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [title, setTitle] = useState('')
  const [rationale, setRationale] = useState('')
  const [choice, setChoice] = useState('recompute')
  const [key] = useState(() => `decision-${crypto.randomUUID()}`)
  const save = useAction(
    () =>
      post(`/workspaces/${state.workspace.id}/research/decisions`, {
        key,
        title,
        rationale,
        choice,
        publication_ids: selected,
        checkpoint_id: state.workspace.current_checkpoint_id,
      }),
    onClose,
    'Research decision recorded against exact evidence.',
  )
  return (
    <Dialog title="Record a research decision" onClose={onClose} wide>
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <Field label="Decision title">
          <input required value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field label="Research choice">
          <select value={choice} onChange={(e) => setChoice(e.target.value)}>
            {['keep', 'discard', 'recompute', 'other'].map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </Field>
        <PublicationChoices
          publications={publications}
          selected={selected}
          onChange={setSelected}
          label="Evidence for this decision"
        />
        <Field label="Decision rationale">
          <textarea
            required
            rows={4}
            value={rationale}
            onChange={(e) => setRationale(e.target.value)}
          />
        </Field>
        <div className="dialog-actions">
          <Button
            type="submit"
            disabled={!selected.length || !state.workspace.current_checkpoint_id}
            loading={save.isPending}
          >
            Record decision
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

export function CheckpointForm({
  state,
  publications,
  campaigns,
  onClose,
}: {
  state: WorkspaceState
  publications: Publication[]
  campaigns: Campaign[]
  onClose: () => void
}) {
  const [title, setTitle] = useState('')
  const [key, setKey] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [rules, setRules] = useState('')
  const [questions, setQuestions] = useState('')
  const [preview, setPreview] = useState<Preview>()
  const data = {
    key,
    title,
    publication_ids: selected,
    campaign_ids: campaigns.slice(0, 30).map((c) => c.id),
    evaluation_rules: rules,
    open_questions: questions
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean),
  }
  const route = `/workspaces/${state.workspace.id}/research/checkpoints`
  const prepare = useAction(() => post<Preview>(route + '/preview', data), setPreview)
  const publish = useAction(
    () => post(route, { ...data, manifest_sha256: preview!.manifest_sha256 }),
    onClose,
    'Resumable research checkpoint published.',
  )
  return (
    <Dialog
      title="Publish a research checkpoint"
      description="Capture selected evidence, decisions, open questions and the current campaign budget state."
      onClose={onClose}
      wide
    >
      {preview ? (
        <>
          <JsonDetails value={preview.manifest} title="Exact research handoff manifest" />
          <p className="mono research-hash">{preview.manifest_sha256}</p>
          <div className="dialog-actions">
            <Button variant="secondary" onClick={() => setPreview(undefined)}>
              Refresh selection
            </Button>
            <Button loading={publish.isPending} onClick={() => publish.mutate()}>
              Publish research checkpoint
            </Button>
          </div>
        </>
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            prepare.mutate()
          }}
        >
          <div className="research-form-grid">
            <Field label="Research checkpoint title">
              <input required value={title} onChange={(e) => setTitle(e.target.value)} />
            </Field>
            <Field label="Research checkpoint key">
              <input
                required
                pattern={RESEARCH_KEY_PATTERN}
                value={key}
                onChange={(e) => setKey(e.target.value)}
              />
            </Field>
          </div>
          <PublicationChoices
            publications={publications}
            selected={selected}
            onChange={setSelected}
          />
          <Field label="Evaluation rules and limitations">
            <textarea required rows={3} value={rules} onChange={(e) => setRules(e.target.value)} />
          </Field>
          <Field label="Open questions (one per line)">
            <textarea rows={3} value={questions} onChange={(e) => setQuestions(e.target.value)} />
          </Field>
          <p className="muted">
            Includes the current state of {Math.min(30, campaigns.length)} campaigns and up to 100
            active tasks.
          </p>
          <div className="dialog-actions">
            <Button type="submit" disabled={!selected.length} loading={prepare.isPending}>
              Preview research checkpoint
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}

export function PairingForm({ state, onClose }: { state: WorkspaceState; onClose: () => void }) {
  const copies = useQuery({
    queryKey: ['working-copies', state.workspace.project_id],
    queryFn: () => api<WorkingCopy[]>(`/working-copies?project_id=${state.workspace.project_id}`),
  })
  const [copyId, setCopy] = useState('')
  const [actions, setActions] = useState<string[]>(['analyze'])
  const [preview, setPreview] = useState<Preview>()
  const [expiry, setExpiry] = useState(0)
  const prepare = useAction(() => {
    const expires = Date.now() / 1000 + 3600
    setExpiry(expires)
    return post<Preview>('/pairings/preview', {
      workspace_id: state.workspace.id,
      working_copy_id: copyId,
      actions,
      expires_at: expires,
    })
  }, setPreview)
  const publish = useAction(
    () =>
      post('/pairings', {
        workspace_id: state.workspace.id,
        working_copy_id: copyId,
        actions,
        expires_at: expiry,
        manifest_sha256: preview!.manifest_sha256,
      }),
    onClose,
    'Working copy paired for one hour.',
  )
  return (
    <Dialog
      title="Authorize a working-copy pairing"
      description="Register the opaque working-copy reference with the local CLI first. Local paths remain on the runner."
      onClose={onClose}
    >
      {preview ? (
        <>
          <JsonDetails value={preview.manifest} title="Scope, endpoint and expiry to authorize" />
          <div className="dialog-actions">
            <Button variant="secondary" onClick={() => setPreview(undefined)}>
              Edit scope
            </Button>
            <Button loading={publish.isPending} onClick={() => publish.mutate()}>
              Authorize pairing
            </Button>
          </div>
        </>
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            prepare.mutate()
          }}
        >
          <Field label="Registered working copy">
            <select required value={copyId} onChange={(e) => setCopy(e.target.value)}>
              <option value="">Choose your registered copy</option>
              {copies.data?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label} · {c.opaque_ref}
                </option>
              ))}
            </select>
          </Field>
          <fieldset className="research-choices">
            <legend>Authorized actions</legend>
            {['analyze', 'local_compute', 'submit_job', 'cancel_job', 'publish_result'].map((a) => (
              <label key={a}>
                <input
                  type="checkbox"
                  checked={actions.includes(a)}
                  onChange={(e) =>
                    setActions(e.target.checked ? [...actions, a] : actions.filter((s) => s !== a))
                  }
                />
                {a.replaceAll('_', ' ')}
              </label>
            ))}
          </fieldset>
          {!copies.data?.length && (
            <p className="muted">
              Run <code>markov studio register-copy --help</code> on your execution endpoint.
            </p>
          )}
          <div className="dialog-actions">
            <Button type="submit" disabled={!copyId || !actions.length} loading={prepare.isPending}>
              Preview pairing scope
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}
