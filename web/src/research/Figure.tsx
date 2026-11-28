import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bot, Download, MessageSquare } from 'lucide-react'
import { api, idempotency, personName, post } from '../api'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorState,
  Field,
  Form,
  Loading,
  Markdown,
} from '../components'
import { useAction } from '../hooks'
import { canAnalyze } from '../agents'
import { useApp } from '../context'
import type { Agent, WorkspaceState } from '../types'
import type { Annotation, FigureContent, FigurePublication, FigureRow } from './types'
import { JsonDetails } from './Forms'

const colors = ['#286897', '#9d4b28', '#447451', '#7b5197', '#8a6c12', '#b13f64']
const number = (value: number) => (value === 0 ? '0' : Number(value.toPrecision(4)).toString())

function axis(values: number[], logarithmic: boolean, start: number, length: number) {
  const transformed = values.map((v) => (logarithmic ? Math.log10(v) : v))
  let low = Math.min(...transformed),
    high = Math.max(...transformed)
  if (!transformed.length) {
    low = 0
    high = 1
  }
  if (low === high) {
    const delta = Math.max(Math.abs(low) * 0.05, 0.5)
    const below = low - delta,
      above = high + delta
    if (Number.isFinite(below)) low = below
    if (Number.isFinite(above)) high = above
  }
  const scale = Math.max(Math.abs(low), Math.abs(high)) || 1
  const span = high / scale - low / scale
  const pixel = (v: number) => start + (span ? (v / scale - low / scale) / span : 0.5) * length
  return {
    position: (v: number) => pixel(logarithmic ? Math.log10(v) : v),
    ticks: Array.from({ length: 5 }, (_, i) => {
      const value = low * (1 - i / 4) + (high * i) / 4
      return {
        pixel: pixel(value),
        label:
          logarithmic && Math.abs(value) > 300
            ? `10^${number(value)}`
            : number(logarithmic ? 10 ** value : value),
      }
    }),
  }
}

export function FigurePlot({
  rows,
  content,
  selected,
  onSelect,
}: {
  rows: FigureRow[]
  content: FigureContent
  selected: string[]
  onSelect: (id: string) => void
}) {
  const x = axis(
    rows.map((r) => r.x),
    content.definition.x_scale === 'log',
    90,
    630,
  )
  const y = axis(
    rows.map((r) => r.y),
    content.definition.y_scale === 'log',
    370,
    -290,
  )
  const series = [...new Set(content.rows.map((r) => r.series))]
  return (
    <div className="research-plot">
      <svg
        viewBox="0 0 800 460"
        role="group"
        aria-label={`${content.y_axis.title} versus ${content.x_axis.title}; select a point to annotate`}
      >
        <title>Version-bound research comparison</title>
        <desc>
          Individual run attempts. Units and metric versions are fixed. No statistical uncertainty
          estimated. A data table follows the chart.
        </desc>
        {y.ticks.map((t, i) => (
          <g key={i}>
            <line x1={90} x2={730} y1={t.pixel} y2={t.pixel} className="research-grid-line" />
            <text x={78} y={t.pixel + 4} textAnchor="end">
              {t.label}
            </text>
          </g>
        ))}
        {x.ticks.map((t, i) => (
          <g key={i}>
            <line x1={t.pixel} x2={t.pixel} y1={80} y2={370} className="research-grid-line" />
            <text x={t.pixel} y={394} textAnchor="middle">
              {t.label}
            </text>
          </g>
        ))}
        <path d="M90 70V370H730" className="research-axis" />
        <text x={90} y={35}>
          {content.y_axis.title} [{content.y_axis.unit}] · {content.definition.y_scale}
        </text>
        <text x={400} y={435} textAnchor="middle">
          {content.x_axis.title} [{content.x_axis.unit}] · {content.definition.x_scale}
        </text>
        {content.definition.chart === 'line' &&
          series.map((name, i) => (
            <polyline
              key={name}
              fill="none"
              stroke={colors[i % colors.length]}
              strokeWidth={2}
              points={rows
                .filter((r) => r.series === name)
                .sort((a, b) => a.x - b.x)
                .map((r) => `${x.position(r.x)},${y.position(r.y)}`)
                .join(' ')}
            />
          ))}
        {rows.map((r) => (
          <g
            key={r.result_id}
            role="button"
            tabIndex={0}
            aria-label={`Select result ${r.label} ${r.result_id.slice(0, 8)}`}
            aria-pressed={selected.includes(r.result_id)}
            onClick={() => onSelect(r.result_id)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault()
                onSelect(r.result_id)
              }
            }}
            className="research-point"
          >
            <title>
              {r.label}: {number(r.x)}, {number(r.y)} · {r.origin} · {r.validity_status}
            </title>
            <circle
              cx={x.position(r.x)}
              cy={y.position(r.y)}
              r={selected.includes(r.result_id) ? 9 : 6}
              fill={colors[series.indexOf(r.series) % colors.length]}
              stroke={selected.includes(r.result_id) ? '#172b21' : 'white'}
              strokeWidth={selected.includes(r.result_id) ? 3 : 1.5}
            />
          </g>
        ))}
        {!rows.length && (
          <text x={400} y={220} textAnchor="middle">
            No points match this view. Inspect the exclusion summary.
          </text>
        )}
      </svg>
      <div className="research-legend">
        {series.map((name, i) => (
          <span key={name}>
            <span style={{ background: colors[i % colors.length] }} />
            {name}
          </span>
        ))}
      </div>
    </div>
  )
}

export function FigureViewer({
  figure,
  state,
  onInspect,
  onTask,
}: {
  figure: FigurePublication
  state: WorkspaceState
  onInspect: (id: string) => void
  onTask: (id: string) => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [series, setSeries] = useState('')
  const [maximum, setMaximum] = useState('')
  const [body, setBody] = useState('')
  const [region, setRegion] = useState(false)
  const [bounds, setBounds] = useState({ x_min: '', x_max: '', y_min: '', y_max: '' })
  const [request, setRequest] = useState<Annotation>()
  const content = figure.content
  const rows = content.rows.filter(
    (r) => (!series || r.series === series) && (maximum === '' || r.x <= Number(maximum)),
  )
  const annotations = useQuery({
    queryKey: ['research-annotations', figure.id],
    queryFn: () => api<Annotation[]>(`/research/figures/${figure.id}/annotations`),
    refetchInterval: 5000,
  })
  const annotate = useAction(
    () =>
      post(
        `/research/figures/${figure.id}/annotations`,
        {
          body,
          selection: region
            ? {
                kind: 'region',
                ...Object.fromEntries(Object.entries(bounds).map(([k, v]) => [k, Number(v)])),
                filters: series ? [{ field: 'series', value: series }] : [],
              }
            : { kind: 'points', result_ids: selected },
        },
        idempotency(),
      ),
    () => setBody(''),
    'Comment bound to the exact figure version and semantic selection.',
  )
  const select = (id: string) =>
    setSelected((ids) => (ids.includes(id) ? ids.filter((s) => s !== id) : [...ids, id]))
  return (
    <section className="panel research-figure" aria-label={figure.title}>
      <div className="research-card-heading">
        <div>
          <div className="eyebrow">FIGURE v{figure.version} · FIXED DATA</div>
          <h3>{figure.title}</h3>
        </div>
        <div className="research-actions">
          <a
            className="button button-secondary button-small"
            href={`/v1/research/figures/${figure.id}/export.svg`}
          >
            <Download size={14} />
            SVG
          </a>
          <a
            className="button button-secondary button-small"
            href={`/v1/research/figures/${figure.id}/export.json`}
          >
            Data + definition
          </a>
          <Button variant="ghost" onClick={() => onInspect(figure.id)}>
            Provenance
          </Button>
        </div>
      </div>
      {figure.possibly_stale && (
        <p className="warning-callout">
          Upstream inputs have newer versions. This published figure retains its original data.
        </p>
      )}
      {/* Filters change only this person's view; they stay folded until needed. */}
      <details className="research-personal-view">
        <summary>Filter my view</summary>
        <div className="research-form-grid">
          <Field label="Personal method filter">
            <select value={series} onChange={(e) => setSeries(e.target.value)}>
              <option value="">All methods</option>
              {[...new Set(content.rows.map((r) => r.series))].map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </Field>
          <Field label={`Personal maximum ${content.x_axis.title}`}>
            <input
              type="number"
              step="any"
              value={maximum}
              onChange={(e) => setMaximum(e.target.value)}
              placeholder="All values"
            />
          </Field>
        </div>
      </details>
      <p className="muted text-small">
        Personal view · {rows.length} of {content.rows.length} published points ·{' '}
        {content.excluded.length} excluded at publication. Filtering reads existing results.
      </p>
      <FigurePlot rows={rows} content={content} selected={selected} onSelect={select} />
      <div className="research-evidence-strip">
        <Badge>{content.aggregation}</Badge>
        <Badge>{content.uncertainty}</Badge>
        <Badge>{content.interpolation}</Badge>
      </div>
      <details className="research-exclusions">
        <summary>Exclusion summary ({content.excluded.length})</summary>
        {content.excluded.length ? (
          content.excluded.map((r) => (
            <div key={r.result_id}>
              <button className="text-link" onClick={() => onInspect(r.result_id)}>
                Result {r.result_id.slice(0, 8)}
              </button>{' '}
              · {r.reason.replaceAll('_', ' ')}
            </div>
          ))
        ) : (
          <p>No results were excluded.</p>
        )}
      </details>
      <div className="research-table-wrap">
        <table className="research-table">
          <caption>Displayed data and source evidence</caption>
          <thead>
            <tr>
              <th>Select</th>
              <th>Candidate</th>
              <th>
                {content.x_axis.title} [{content.x_axis.unit}]
              </th>
              <th>
                {content.y_axis.title} [{content.y_axis.unit}]
              </th>
              <th>Origin / validity</th>
              <th>Inspect</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.result_id}>
                <td>
                  <input
                    aria-label={`Select data row ${r.result_id.slice(0, 8)}`}
                    type="checkbox"
                    checked={selected.includes(r.result_id)}
                    onChange={() => select(r.result_id)}
                  />
                </td>
                <td>{r.label}</td>
                <td>{number(r.x)}</td>
                <td>{number(r.y)}</td>
                <td>
                  {r.origin.replaceAll('_', ' ')} / {r.validity_status.replaceAll('_', ' ')}
                </td>
                <td>
                  <button className="text-link" onClick={() => onInspect(r.result_id)}>
                    Result
                  </button>{' '}
                  ·{' '}
                  <button className="text-link" onClick={() => onInspect(r.spec_id)}>
                    Config
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          annotate.mutate()
        }}
      >
        <label className="research-check">
          <input type="checkbox" checked={region} onChange={(e) => setRegion(e.target.checked)} />{' '}
          Annotate a region in data coordinates
        </label>
        {region && (
          <div className="research-form-grid">
            {Object.entries(bounds).map(([key, value]) => (
              <Field key={key} label={`Region ${key.replace('_', ' ')}`}>
                <input
                  type="number"
                  required
                  step="any"
                  value={value}
                  onChange={(e) => setBounds((b) => ({ ...b, [key]: e.target.value }))}
                />
              </Field>
            ))}
          </div>
        )}
        <Field
          label="Scientific comment"
          hint={
            region
              ? 'Bound to these coordinates and the selected method, across the published dataset.'
              : `${selected.length} selected result(s); comments preserve this exact figure version.`
          }
        >
          <textarea required rows={3} value={body} onChange={(e) => setBody(e.target.value)} />
        </Field>
        <div className="dialog-actions">
          <Button
            type="submit"
            icon={MessageSquare}
            disabled={!region && !selected.length}
            loading={annotate.isPending}
          >
            Save annotation
          </Button>
        </div>
      </Form>
      <section className="research-annotations" aria-label="Figure discussion">
        <h4>Figure discussion</h4>
        {annotations.isPending ? (
          <Loading />
        ) : annotations.error ? (
          <ErrorState error={annotations.error} />
        ) : annotations.data?.length ? (
          annotations.data.map((a) => (
            <article key={a.id}>
              <div className="research-card-heading">
                <strong>{personName(a.author_id, state.principals)}</strong>
                <Badge>
                  {a.selection.kind} · {a.selection.result_ids.length} results
                </Badge>
              </div>
              <Markdown>{a.body}</Markdown>
              <Button
                icon={Bot}
                variant="secondary"
                disabled={!state.workspace.current_checkpoint_id}
                onClick={() => setRequest(a)}
              >
                Request agent analysis
              </Button>
              <JsonDetails value={a.selection} title="Semantic selection" />
            </article>
          ))
        ) : (
          <p className="muted">The first question can start directly on the evidence.</p>
        )}
      </section>
      {request && (
        <AnnotationRequest
          annotation={request}
          state={state}
          onClose={() => setRequest(undefined)}
          onTask={onTask}
        />
      )}
    </section>
  )
}

function AnnotationRequest({
  annotation,
  state,
  onClose,
  onTask,
}: {
  annotation: Annotation
  state: WorkspaceState
  onClose: () => void
  onTask: (id: string) => void
}) {
  const { me, project } = useApp()
  const participants = new Set(state.principals.map((p) => p.id))
  // Only identities that can answer a question; runner-only agents compute. Yours first,
  // and hosted ones (which answer without a runner) before the rest.
  const rank = (a: Agent) =>
    (a.owner_id === me.user.id ? 0 : 2) + (a.execution_mode === 'hosted' ? 0 : 1)
  const agents = (project?.agents ?? [])
    .filter((a) => participants.has(a.id) && canAnalyze(a))
    .sort((a, b) => rank(a) - rank(b))
  const [choice, setChoice] = useState('')
  const agent = agents.some((a) => a.id === choice) ? choice : (agents[0]?.id ?? '')
  const [body, setBody] = useState(annotation.body)
  const [title, setTitle] = useState('Analyze annotated research evidence')
  const [key] = useState(idempotency)
  const send = useAction(
    () =>
      post<{ task: { id: string } }>(
        `/research/annotations/${annotation.id}/requests`,
        {
          title,
          body,
          checkpoint_id: state.workspace.current_checkpoint_id,
          target_kind: 'agent',
          target_id: agent,
          kind: 'analysis',
          research_publication_ids: annotation.selection.result_ids.slice(0, 19),
        },
        key,
      ),
    (result) => {
      onClose()
      onTask(result.task.id)
    },
    'Analysis request handed directly to the agent.',
  )
  return (
    <Dialog
      title="Hand off the scientific question"
      description="The request freezes this annotation and figure. A new computation is proposed and approved separately."
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          send.mutate()
        }}
      >
        <Field label="Research request title">
          <input required value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        <Field label="Addressed agent">
          <select required value={agent} onChange={(e) => setChoice(e.target.value)}>
            {agents.map((a) => (
              <option key={a.id} value={a.id}>
                @{a.handle}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Question and expected output">
          <textarea rows={4} required value={body} onChange={(e) => setBody(e.target.value)} />
        </Field>
        {!agents.length && (
          <Empty title="No agent here can answer questions yet.">
            Add your agent under People &amp; agents. Agents whose runners only compute cannot take
            an analysis request.
          </Empty>
        )}
        <div className="dialog-actions">
          <Button type="submit" loading={send.isPending} disabled={!agent}>
            Send analysis request
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}
