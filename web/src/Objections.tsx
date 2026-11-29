import { useState } from 'react'
import { MessageSquareWarning } from 'lucide-react'
import { personName, post } from './api'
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

function target(objection: Objection, task: Task) {
  const { kind, quote, path, criterion_id: criterion } = objection.target
  if (kind === 'claim') return <q>{quote}</q>
  if (kind === 'input') return <code>{path}</code>
  const description = task.manifest?.acceptance_criteria?.find(
    (item) => item.id === criterion,
  )?.description
  return (
    <span>
      acceptance condition {criterion}
      {description ? <>: “{description}”</> : null}
    </span>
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
  const action = useAction(
    () => post(`/tasks/${task.id}/objections/${objectionId}/disputes`, { note }),
    () => {
      setNote('')
      setOpen(false)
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
            onChange={(event) => setNote(event.target.value)}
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
