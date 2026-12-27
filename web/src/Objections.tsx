import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { MessageSquareWarning } from 'lucide-react'
import { idempotency, personName, post } from './api'
import { Badge, Button, Field, Form } from './components'
import { useApp } from './context'
import { useAction } from './hooks'
import type { Objection, Task } from './types'

const SEATS = { challenger: 'Challenger', gap_finder: 'Gap-finder' }
const STATUS = {
  addressed: ['Addressed', 'sage'],
  rejected: ['Rejected', 'amber'],
  open: ['Open', 'blue'],
} as const
const SEVERITY_TONE = { blocker: 'red', major: 'amber', minor: 'neutral' } as const

function target(objection: Objection, task: Task, lookupCriteria = true) {
  if (!objection.target) return <span>the draft</span>
  const { kind, quote, path, criterion_id: criterion } = objection.target
  if (kind === 'claim') return <q>{quote ?? ''}</q>
  if (kind === 'input') return <code>{path ?? ''}</code>
  const description = lookupCriteria
    ? task.manifest?.acceptance_criteria?.find((item) => item.id === criterion)?.description
    : undefined
  return (
    <span>
      acceptance condition {criterion ?? 'unknown'}
      {description ? <>: “{description}”</> : null}
    </span>
  )
}

/** Open or disputed objections frozen from a prior result into a follow-up task. */
export function CarriedObjections({ task }: { task: Task }) {
  const { project } = useApp()
  const carried = task.manifest?.open_objections ?? []
  const omitted = task.manifest?.open_objections_omitted ?? 0
  if (!carried.length && !omitted) return null
  const people = [...(project?.members ?? []), ...(project?.agents ?? [])]
  return (
    <section className="carried-objections" aria-labelledby={`carried-objections-${task.id}`}>
      <h3 id={`carried-objections-${task.id}`}>Carried open objections ({carried.length})</h3>
      <p className="muted text-small">
        Frozen from the prior result into this follow-up's context. Open or disputed objections stay
        visible until a critique round answers them again.
      </p>
      {omitted > 0 && (
        <p className="warning-callout">
          {omitted} additional open or disputed{' '}
          {omitted === 1 ? 'objection was' : 'objections were'} omitted from this task's frozen
          context (at most 20 are carried).
        </p>
      )}
      {!!carried.length && (
        <ol className="objection-list">
          {carried.map((objection, itemIndex) => {
            const status = objection.disposition?.status
            const statusMeta = status ? STATUS[status] : null
            const disputeNotes = Array.isArray(objection.disputes) ? objection.disputes : []
            const citations = Array.isArray(objection.citations) ? objection.citations : []
            const totalDisputes = objection.dispute_count ?? disputeNotes.length
            const sourceTaskId =
              typeof objection.source_task_id === 'string' ? objection.source_task_id : ''
            const kindLabel =
              typeof objection.kind === 'string' ? objection.kind.replaceAll('_', ' ') : 'objection'
            const seatLabel = SEATS[objection.seat] ?? objection.seat ?? 'Critique seat'
            const severityTone = SEVERITY_TONE[objection.severity] ?? 'neutral'
            return (
              <li
                key={`${sourceTaskId || 'prior'}:${objection.id ?? itemIndex}`}
                className={objection.severity === 'blocker' ? 'objection blocker' : 'objection'}
              >
                <div className="objection-header">
                  <b>{objection.id}</b>
                  <Badge tone={severityTone}>{objection.severity ?? 'minor'}</Badge>
                  <span>{kindLabel}</span>
                  <small>
                    {seatLabel} · {personName(objection.agent_id, people)}
                  </small>
                  {sourceTaskId && (
                    <Link
                      className="text-link carried-source-link"
                      to={`/explorations/${task.workspace_id}?task=${sourceTaskId}`}
                    >
                      From task {sourceTaskId.slice(0, 8)}
                    </Link>
                  )}
                </div>
                <p className="objection-target">On {target(objection, task, false)}</p>
                <p>{objection.rationale}</p>
                {!!citations.length && (
                  <small className="muted">Cites {citations.join(', ')}</small>
                )}
                {statusMeta && (
                  <div className="disposition">
                    <Badge tone={statusMeta[1]}>Prior: {statusMeta[0]}</Badge>
                    {status === 'addressed' ? (
                      <q>{objection.disposition.passage}</q>
                    ) : (
                      <span>{objection.disposition.rationale ?? 'No reason given.'}</span>
                    )}
                  </div>
                )}
                {disputeNotes.map((note, index) => (
                  <blockquote
                    key={`${sourceTaskId || 'prior'}:${objection.id ?? itemIndex}:dispute:${index}`}
                    className="objection-dispute"
                  >
                    <b>Disputed:</b> {note}
                  </blockquote>
                ))}
                {totalDisputes > disputeNotes.length && (
                  <small className="muted">
                    Showing the latest {disputeNotes.length} of {totalDisputes} disagreements
                    carried into this task.
                  </small>
                )}
              </li>
            )
          })}
        </ol>
      )}
    </section>
  )
}

/** The critique seats' objections and how the synthesis disposed of each. */
export function ObjectionLedger({ task, canDispute }: { task: Task; canDispute: boolean }) {
  const { project } = useApp()
  const ledger = task.result?.ledger
  if (!ledger) return null
  const state = task.result?.ledger_state
  const people = [...(project?.members ?? []), ...(project?.agents ?? [])]
  const dispositions = new Map(ledger.dispositions.map((item) => [item.objection_id, item]))
  const disputes = task.objection_disputes ?? []
  const blockers = [...(state?.open_blockers ?? []), ...(state?.rejected_blockers ?? [])]
  const unstructured = (ledger.seats ?? []).filter((seat) => !seat.structured)
  return (
    <section className="objection-ledger" aria-labelledby={`ledger-${task.id}`}>
      <h4 id={`ledger-${task.id}`}>Objections and how the synthesis answered them</h4>
      <p className="muted text-small">
        Raised by the critique seats against the draft. Each answer is the lead agent's own claim;
        agreement between models is not verification.
      </p>
      {!!blockers.length && (
        <p className="warning-callout">
          {blockers.length} blocker{blockers.length === 1 ? ' is' : 's are'} open or rejected:{' '}
          {blockers.join(', ')}. Check {blockers.length === 1 ? 'it' : 'them'} before accepting.
        </p>
      )}
      {unstructured.map((seat) => (
        <p className="warning-callout" key={seat.role}>
          The {SEATS[seat.role].toLowerCase()} ({personName(seat.agent_id, people)}) returned no
          structured objections. Its review is in the discussion but not in this ledger.
        </p>
      ))}
      {!ledger.objections.length && !unstructured.length && (
        <p className="muted">The critique seats raised no objections.</p>
      )}
      <ol className="objection-list">
        {ledger.objections.map((objection) => {
          const disposition = dispositions.get(objection.id)
          const [label, tone] = STATUS[disposition?.status ?? 'open']
          const blocker = blockers.includes(objection.id)
          return (
            <li key={objection.id} className={blocker ? 'objection blocker' : 'objection'}>
              <div className="objection-header">
                <b>{objection.id}</b>
                <Badge tone={SEVERITY_TONE[objection.severity]}>{objection.severity}</Badge>
                <span>{objection.kind.replaceAll('_', ' ')}</span>
                <small>
                  {SEATS[objection.seat]} · {personName(objection.agent_id, people)}
                </small>
              </div>
              <p className="objection-target">On {target(objection, task)}</p>
              <p>{objection.rationale}</p>
              {!!objection.citations.length && (
                <small className="muted">Cites {objection.citations.join(', ')}</small>
              )}
              <div className="disposition">
                <Badge tone={tone}>{label}</Badge>
                {disposition?.status === 'addressed' ? (
                  <q>{disposition.passage}</q>
                ) : (
                  <span>{disposition?.rationale ?? 'No reason given.'}</span>
                )}
              </div>
              {state?.unlocated_passages.includes(objection.id) && (
                <small className="disposition-warning">
                  The quoted revision does not appear in the published result.
                </small>
              )}
              {disputes
                .filter((dispute) => dispute.objection_id === objection.id)
                .map((dispute) => (
                  <blockquote key={dispute.id} className="objection-dispute">
                    <b>{personName(dispute.author_id, people)} disagrees:</b> {dispute.note}
                  </blockquote>
                ))}
              {canDispute && <DisputeForm task={task} objectionId={objection.id} />}
            </li>
          )
        })}
      </ol>
    </section>
  )
}

function DisputeForm({ task, objectionId }: { task: Task; objectionId: string }) {
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState('')
  // Retain the exact Idempotency-Key across retries of the same note; rotate on edit or success.
  const key = useRef(idempotency())
  const action = useAction(
    () => post(`/tasks/${task.id}/objections/${objectionId}/disputes`, { note }, key.current),
    () => {
      setNote('')
      setOpen(false)
      key.current = idempotency()
    },
    'Your disagreement is recorded. The result itself does not change.',
  )
  if (!open)
    return (
      <Button variant="ghost" icon={MessageSquareWarning} onClick={() => setOpen(true)}>
        Disagree with {objectionId}
      </Button>
    )
  return (
    <div className="dispute-form">
      <Form
        onSubmit={(event) => {
          event.preventDefault()
          action.mutate()
        }}
      >
        <Field label={`Why you disagree with how ${objectionId} was handled`}>
          <textarea
            required
            autoFocus
            rows={3}
            maxLength={16000}
            value={note}
            onChange={(event) => {
              setNote(event.target.value)
              key.current = idempotency()
            }}
          />
        </Field>
        <div className="dialog-actions">
          <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button type="submit" loading={action.isPending} disabled={!note.trim()}>
            Record disagreement
          </Button>
        </div>
      </Form>
    </div>
  )
}
