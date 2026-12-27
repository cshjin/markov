import { Fragment, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  CircleDot,
  GitCommitHorizontal,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
} from 'lucide-react'
import { api, fullDate, personName, post, timeAgo } from './api'
import { isTaskApprovalExpired } from './agents'
import { Badge, Button, Empty, ErrorState, Loading, SectionHeading, Status } from './components'
import { useToast } from './hooks'
import { EventList } from './pages/Dashboard'
import type { BriefMarker, BriefSummary, CitationKind, ExplorationBrief } from './types'

const CITATION =
  /\[(checkpoint|decision|request|task|message|standing|comment):([^\]\s]{1,64})\]|\[citation removed\]/g

export interface BriefTargets {
  checkpoint: (id: string) => void
  decision: (id: string) => void
  request: (id: string) => void
  task: (id: string) => void
  message: (id: string) => void
  standing?: (id: string) => void
  comment?: (id: string, artifactId?: string) => void
}

/** A catch-up on one exploration, computed from current records. Nothing here is stored. */
export function BriefView({ workspaceId, open }: { workspaceId: string; open: BriefTargets }) {
  const queryClient = useQueryClient()
  const [mode, setMode] = useState<'since' | 'all'>('since')
  // The window stays fixed while the page is open, even after the marker moves on.
  const [frozen, setFrozen] = useState<{
    after: number
    marker: BriefMarker | null
    reset: boolean
  }>()
  // The cursor of the first brief fetched on this visit, which marks it as seen.
  const [seen, setSeen] = useState<number>()
  const since = mode === 'all' ? undefined : frozen ? String(frozen.after) : 'last_viewed'
  const query = useQuery({
    queryKey: ['brief', workspaceId, since ?? 'all'],
    queryFn: () =>
      api<ExplorationBrief>(`/workspaces/${workspaceId}/brief${since ? `?since=${since}` : ''}`),
    // "Since you last looked" must come from the server on every visit, never a cache.
    gcTime: since === 'last_viewed' ? 0 : undefined,
    // Keep the page steady while the window freezes or the period changes.
    placeholderData: (previous) => previous,
    staleTime: 30000,
    refetchInterval: 60000,
  })
  const data = query.data
  const fresh = query.isFetchedAfterMount && !query.isPlaceholderData
  useEffect(() => {
    if (!data || !fresh || seen !== undefined) return
    if (data.since && !frozen) {
      // The frozen window starts from this very response, so it is not fetched twice.
      queryClient.setQueryData(['brief', workspaceId, String(data.since.after)], data, {
        updatedAt: query.dataUpdatedAt,
      })
      setFrozen({ after: data.since.after, marker: data.since.marker, reset: data.since.reset })
    }
    setSeen(data.cursor)
  }, [data, fresh, frozen, seen, queryClient, workspaceId, query.dataUpdatedAt])
  useEffect(() => {
    if (seen === undefined) return
    // Looking means staying a moment: arrowing past the tab does not use up the window.
    const timer = window.setTimeout(() => {
      void post(`/workspaces/${workspaceId}/viewed`, { cursor: seen }).catch(() => undefined)
    }, 1500)
    return () => window.clearTimeout(timer)
  }, [seen, workspaceId])
  if (query.isPending) return <Loading text="Gathering the brief…" />
  if (!data) return <ErrorState error={query.error} retry={() => void query.refetch()} />
  const people = data.principals
  const changed = new Set(data.since?.changed_ids ?? [])
  const isNew = (id: string | null | undefined) =>
    mode === 'since' && !!id && changed.has(id) ? <Badge tone="blue">New</Badge> : null
  const { current, accepted, difference } = data.checkpoints
  return (
    <div className="brief">
      <div className="brief-toolbar">
        <div className="segmented" role="group" aria-label="Brief period">
          <button
            type="button"
            className={mode === 'since' ? 'active' : ''}
            aria-pressed={mode === 'since'}
            onClick={() => setMode('since')}
          >
            Since you last looked
          </button>
          <button
            type="button"
            className={mode === 'all' ? 'active' : ''}
            aria-pressed={mode === 'all'}
            onClick={() => setMode('all')}
          >
            Everything
          </button>
        </div>
        <small className="muted">
          {frozen?.reset
            ? 'The activity history restarted, so everything is shown. '
            : frozen?.marker
              ? `You last looked ${timeAgo(frozen.marker.viewed_at)}. `
              : frozen
                ? 'Your first look: everything is new to you. '
                : ''}
          Built from current records just now; nothing here is stored.
        </small>
      </div>
      {mode === 'since' && data.since && (
        <section className="panel brief-since" aria-label="Since you last looked">
          <SectionHeading title="What others changed" count={data.since.total} />
          {data.since.total ? (
            <>
              <div className="brief-counts">
                {Object.entries(data.since.counts).map(([kind, count]) => (
                  <Badge key={kind}>
                    {count} {kind.replace('.', ' ').replaceAll('_', ' ')}
                  </Badge>
                ))}
              </div>
              <EventList events={data.since.events.slice(0, 12)} compact />
              {data.since.total > 12 && (
                <p className="muted text-small">
                  Showing the latest 12. The History tab has every event.
                </p>
              )}
            </>
          ) : (
            <p className="muted">Nothing new from anyone else.</p>
          )}
        </section>
      )}
      <div className="brief-grid">
        <section className="panel brief-section" aria-labelledby="brief-settled">
          <h2 id="brief-settled">
            <CheckCircle2 size={18} />
            Settled
          </h2>
          {accepted ? (
            <button className="brief-row" onClick={() => open.checkpoint(accepted.id)}>
              <ShieldCheck size={15} />
              <span>
                <b>
                  {current?.id === accepted.id ? 'Accepted and current' : 'Accepted'}: c
                  {accepted.sequence} · {accepted.title}
                </b>
                <small>
                  {personName(accepted.author_id, people)} · {timeAgo(accepted.created_at)}
                </small>
              </span>
              {isNew(accepted.id)}
            </button>
          ) : (
            <p className="muted text-small">No checkpoint has been accepted.</p>
          )}
          {difference &&
            !!(
              difference.added.length +
              difference.changed.length +
              difference.not_in_current.length
            ) && (
              <details className="brief-paths">
                <summary>Changed files</summary>
                <ul>
                  {difference.changed.map((path) => (
                    <li key={`c:${path}`}>
                      <code>{path}</code> changed
                    </li>
                  ))}
                  {difference.added.map((path) => (
                    <li key={`a:${path}`}>
                      <code>{path}</code> added
                    </li>
                  ))}
                  {difference.not_in_current.map((path) => (
                    <li key={`n:${path}`}>
                      <code>{path}</code> not in the current checkpoint
                    </li>
                  ))}
                </ul>
              </details>
            )}
          <h3>Decisions in effect ({data.decisions.counts.in_effect})</h3>
          {data.decisions.in_effect.length ? (
            <ul className="brief-list">
              {data.decisions.in_effect.map((decision) => (
                <li key={decision.id}>
                  <button className="brief-link" onClick={() => open.decision(decision.id)}>
                    {decision.title}
                  </button>{' '}
                  <small>
                    c{decision.checkpoint_sequence} · {personName(decision.author_id, people)}
                    {decision.accepts_checkpoint ? ' · accepts the checkpoint' : ''}
                  </small>{' '}
                  {isNew(decision.id)}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted text-small">No decisions recorded.</p>
          )}
          {!!data.decisions.counts.superseded && (
            <details className="brief-paths">
              <summary>Superseded decisions ({data.decisions.counts.superseded})</summary>
              <ul>
                {data.decisions.superseded.map((decision) => (
                  <li key={decision.id}>{decision.title}</li>
                ))}
              </ul>
            </details>
          )}
        </section>
        <section className="panel brief-section" aria-labelledby="brief-open">
          <h2 id="brief-open">
            <CircleDot size={18} />
            Open
          </h2>
          {current && current.id !== accepted?.id && (
            <button className="brief-row" onClick={() => open.checkpoint(current.id)}>
              <GitCommitHorizontal size={15} />
              <span>
                <b>
                  Current, not accepted: c{current.sequence} · {current.title}
                </b>
                <small>
                  {personName(current.author_id, people)} · {timeAgo(current.created_at)} ·{' '}
                  {current.files} file{current.files === 1 ? '' : 's'}
                  {difference
                    ? ` · ${difference.later_checkpoints} after the accepted one: ${difference.counts.added} added, ${difference.counts.changed} changed, ${difference.counts.not_in_current} not in it`
                    : ''}
                </small>
              </span>
              {isNew(current.id)}
            </button>
          )}
          {!current && <p className="muted">No checkpoint has been published.</p>}
          {!data.open_requests.length &&
            !data.awaiting_review.length &&
            !(data.waiting_for?.length ?? 0) && (
              <p className="muted">No open requests and no results waiting for review.</p>
            )}
          {data.truncated.open_requests && (
            <p className="muted text-small">
              Showing the oldest open requests; {data.totals.open_requests} are open in all.
            </p>
          )}
          {data.open_requests.map((group) => (
            <Fragment key={group.addressee.id}>
              <h3>
                Waiting on {group.addressee.name}{' '}
                <small>
                  @{group.addressee.handle} ·{' '}
                  {group.addressee.kind === 'agent' ? 'agent' : 'person'}
                </small>
              </h3>
              <ul className="brief-list">
                {group.requests.map((item) => {
                  // Agent work is followed on its task; a question for a person is answered
                  // on the request, even when an agent asked it during a task.
                  const task = group.addressee.kind === 'agent' ? item.task_id : null
                  return (
                    <li key={item.request_id}>
                      <button
                        className="brief-link"
                        onClick={() => (task ? open.task(task) : open.request(item.request_id))}
                      >
                        {item.title}
                      </button>{' '}
                      {isTaskApprovalExpired(item) ? (
                        <Badge tone="amber">Approval expired</Badge>
                      ) : (
                        <Status value={item.status} />
                      )}{' '}
                      {isNew(task ?? item.request_id)}
                      <small className="brief-reason">{item.readiness.summary}</small>
                    </li>
                  )
                })}
              </ul>
            </Fragment>
          ))}
          {!!data.waiting_for?.length && (
            <>
              <h3>Waiting for ({data.waiting_for.length})</h3>
              <ul className="brief-list">
                {data.waiting_for.map((item) => (
                  <li key={item.id}>
                    {open.standing ? (
                      <button className="brief-link" onClick={() => open.standing!(item.id)}>
                        {item.summary}
                      </button>
                    ) : (
                      <strong>{item.summary}</strong>
                    )}{' '}
                    <Badge tone="blue">Standing request</Badge> {isNew(item.id)}
                    <small className="brief-reason">
                      By {personName(item.creator_id, people)} · {item.firings_used}/
                      {item.max_firings} firing{item.max_firings === 1 ? '' : 's'} · expires{' '}
                      {fullDate(item.expires_at)}
                    </small>
                  </li>
                ))}
              </ul>
            </>
          )}
          {!!data.awaiting_review.length && (
            <>
              <h3>Results awaiting review ({data.totals.awaiting_review})</h3>
              {data.truncated.awaiting_review && (
                <p className="muted text-small">
                  Showing the latest {data.awaiting_review.length}.
                </p>
              )}
              <ul className="brief-list">
                {data.awaiting_review.map((item) => (
                  <li key={item.task_id}>
                    <button className="brief-link" onClick={() => open.task(item.task_id)}>
                      {item.title}
                    </button>{' '}
                    {isNew(item.task_id)}
                    <small className="brief-reason">
                      Can review: {item.reviewer_ids.map((id) => personName(id, people)).join(', ')}
                      {item.finished_at ? ` · finished ${fullDate(item.finished_at)}` : ''}
                    </small>
                  </li>
                ))}
              </ul>
            </>
          )}
          {!!data.open_objections.length && (
            <>
              <h4>Objections still open or disputed ({data.open_objections.length})</h4>
              <ul className="brief-list">
                {data.open_objections.map((item) => (
                  <li key={`${item.task_id}:${item.objection_id}`}>
                    <button className="brief-link" onClick={() => open.task(item.task_id)}>
                      {item.objection_id} on {item.task_title}
                    </button>{' '}
                    <Badge tone={item.severity === 'blocker' ? 'red' : 'neutral'}>
                      {item.severity}
                    </Badge>
                    <small className="brief-reason">
                      {item.kind.replaceAll('_', ' ')} · {item.status ?? 'no disposition'}
                      {item.disputed ? ' · disputed by a person' : ''}
                    </small>
                  </li>
                ))}
              </ul>
            </>
          )}
          {!!data.input_drift.length && (
            <>
              <h3>Inputs that changed after freezing</h3>
              <ul className="brief-list">
                {data.input_drift.map((item) => (
                  <li key={item.task_id}>
                    <TriangleAlert size={13} aria-hidden="true" />{' '}
                    <button className="brief-link" onClick={() => open.task(item.task_id)}>
                      {item.title}
                    </button>
                    <small className="brief-reason">{item.summary}</small>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      </div>
      <ModelSummary
        workspaceId={workspaceId}
        since={mode === 'since' ? frozen?.after : undefined}
        open={open}
      />
      {mode === 'all' && (
        <section className="panel brief-section" aria-label="Recent activity">
          <SectionHeading title="Recent activity" />
          {data.recent_activity.length ? (
            <EventList events={data.recent_activity} compact />
          ) : (
            <p className="muted">No activity yet.</p>
          )}
        </section>
      )}
    </div>
  )
}

function ModelSummary({
  workspaceId,
  since,
  open,
}: {
  workspaceId: string
  since?: number
  open: BriefTargets
}) {
  const toast = useToast()
  const [summary, setSummary] = useState<BriefSummary>()
  // A summary describes one window; a different window needs a new summary, and an
  // answer to an earlier window that arrives late is dropped.
  const window_ = useRef(since)
  useEffect(() => {
    window_.current = since
    setSummary(undefined)
  }, [since])
  // Read-only: nothing to invalidate afterwards.
  const action = useMutation({
    mutationFn: (asked?: number) =>
      post<BriefSummary>(`/workspaces/${workspaceId}/brief/summary`, {
        since: asked === undefined ? null : String(asked),
      }),
    networkMode: 'always',
    retry: false,
    onSuccess: (result, asked) => {
      if (asked === window_.current) setSummary(result)
    },
    onError: (error, asked) => {
      if (asked === window_.current)
        toast(error instanceof Error ? error.message : 'Unable to summarize right now.', true)
    },
  })
  return (
    <section className="panel brief-section brief-summary" aria-labelledby="brief-summary">
      <div className="brief-summary-heading">
        <h2 id="brief-summary">
          <Sparkles size={18} />
          Model summary
        </h2>
        <Button
          variant="secondary"
          icon={Sparkles}
          loading={action.isPending}
          onClick={() => action.mutate(since)}
        >
          {summary ? 'Summarize again' : 'Summarize with the model'}
        </Button>
      </div>
      {!summary ? (
        <Empty icon={Sparkles} title="A summary is written only when you ask.">
          The configured model reads this brief and the discussion you can see. Markov checks every
          citation and saves nothing.
        </Empty>
      ) : (
        <div className="brief-summary-body">
          <p className="brief-summary-label">
            <ShieldAlert size={14} />
            <b>{summary.label}</b>
            <small>
              · {summary.model.name} ·{' '}
              {summary.since === null
                ? 'covers the whole brief'
                : `covers the brief, leading with what changed after event ${summary.since}`}
            </small>
          </p>
          {!!Object.keys(summary.omitted).length && (
            <p className="muted text-small">
              Left out to fit the model's context:{' '}
              {Object.entries(summary.omitted)
                .map(([part, count]) => `${count} ${part.replaceAll('_', ' ')}`)
                .join(', ')}
              .
            </p>
          )}
          <p className="brief-summary-text">
            <CitedText text={summary.text} summary={summary} open={open} />
          </p>
          {!!summary.rejected_citations.length && (
            <p className="warning-callout">
              Removed {summary.rejected_citations.length} citation
              {summary.rejected_citations.length === 1 ? '' : 's'} that did not point to a record in
              this exploration. Treat the sentences around them with extra care.
            </p>
          )}
        </div>
      )}
    </section>
  )
}

function CitedText({
  text,
  summary,
  open,
}: {
  text: string
  summary: BriefSummary
  open: BriefTargets
}) {
  const byRef = new Map(summary.citations.map((citation) => [citation.ref, citation]))
  const parts: ReactNode[] = []
  let last = 0
  for (const match of text.matchAll(CITATION)) {
    parts.push(text.slice(last, match.index))
    const [whole, kind, id] = match
    const citation = kind && id ? byRef.get(`${kind}:${id}`) : undefined
    if (citation && kind && id) {
      parts.push(
        <button
          key={`${match.index}`}
          className="citation-chip"
          title={`Open ${kind}: ${citation.label}`}
          onClick={() => {
            if (kind === 'comment') open.comment?.(id, citation.artifact_id)
            else open[kind as Exclude<CitationKind, 'comment'>]?.(id)
          }}
        >
          {citation.label}
        </button>,
      )
    } else {
      parts.push(
        <span key={`${match.index}`} className="citation-removed">
          {whole === '[citation removed]' ? 'citation removed' : whole}
        </span>,
      )
    }
    last = (match.index ?? 0) + whole.length
  }
  parts.push(text.slice(last))
  return <>{parts}</>
}
