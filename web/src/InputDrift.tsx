import { Link } from 'react-router-dom'
import { GitCompareArrows, RefreshCw } from 'lucide-react'
import { Button } from './components'
import type { InputDrift, InputDriftItem, Task } from './types'

const reviewLabel = (status?: string | null) => (status ?? 'unreviewed').replaceAll('_', ' ')

function plural(count: number, noun: string) {
  return `${count} ${noun}${count === 1 ? '' : 's'}`
}

function DriftItem({
  item,
  drift,
  workspaceId,
  onArtifact,
}: {
  item: InputDriftItem
  drift: InputDrift
  workspaceId: string
  onArtifact: (id: string) => void
}) {
  switch (item.code) {
    case 'checkpoint_advanced':
      return (
        <>
          {plural(item.checkpoints ?? 0, 'newer checkpoint')}
          {item.inputs_affected ? '.' : ', none of which changes these inputs.'}
          {!!item.added_paths?.length && (
            <>
              {' '}
              New in c{drift.current.sequence}:{' '}
              {item.added_paths.map((path, index) => (
                <span key={path}>
                  {index > 0 && ', '}
                  <code>{path}</code>
                </span>
              ))}
              {item.added_paths_omitted ? ` and ${item.added_paths_omitted} more` : ''}.
            </>
          )}
        </>
      )
    case 'input_changed':
      return (
        <>
          <code>{item.path}</code> changed in c{drift.current.sequence}.{' '}
          {item.current_artifact_id && (
            <button
              type="button"
              className="text-link"
              onClick={() => onArtifact(item.current_artifact_id!)}
            >
              View the current version
            </button>
          )}
        </>
      )
    case 'input_removed':
      return item.deleted_in_sequence ? (
        <>
          <code>{item.path}</code> was deleted in c{item.deleted_in_sequence}.
        </>
      ) : (
        <>
          <code>{item.path}</code> is not in c{drift.current.sequence}.
        </>
      )
    case 'decision_superseded':
      return (
        <>
          Decision “{item.title}” was superseded by “{item.superseded_by_title}”
          {item.in_effect_id && item.in_effect_id !== item.superseded_by
            ? `; “${item.in_effect_title}” is now in effect`
            : ''}
          .
        </>
      )
    case 'decision_added':
      return (
        <>
          New decision on c{drift.basis.sequence}: “{item.title}”
          {item.accepts_checkpoint ? ', which accepts that checkpoint' : ''}.
        </>
      )
    case 'response_added':
      return (
        <>
          New human answer on c{drift.basis.sequence}: “{item.title}”.
        </>
      )
    case 'source_review_changed':
      return (
        <>
          Source result{' '}
          <Link to={`/explorations/${workspaceId}?task=${item.task_id}`}>“{item.title}”</Link> is
          now {reviewLabel(item.current_review_status)} (it was{' '}
          {reviewLabel(item.frozen_review_status)}).
        </>
      )
  }
}

/** What changed after a task's inputs were frozen. Informative only; nothing reruns. */
export function DriftPanel({
  task,
  onArtifact,
  onRerun,
}: {
  task: Task
  onArtifact: (id: string) => void
  onRerun?: () => void
}) {
  const drift = task.input_drift
  const published = task.result?.drift_at_publication
  if (!drift || (!drift.items.length && !published?.material)) return null
  const moved = drift.current.sequence !== null && drift.current.sequence !== drift.basis.sequence
  return (
    <section className={`drift-panel${drift.material ? ' material' : ''}`} aria-label="Input drift">
      <h3>
        <GitCompareArrows size={16} aria-hidden="true" />
        {drift.material
          ? 'Inputs changed after this task was frozen.'
          : drift.items.length
            ? 'Newer shared state. This task’s inputs are unchanged.'
            : 'This task’s inputs are current.'}
      </h3>
      <p>
        Its inputs stay fixed to c{drift.basis.sequence}
        {moved ? `; the current checkpoint is c${drift.current.sequence}` : ''}. Drift informs
        review. It never changes this task or its result.
      </p>
      {!!drift.items.length && (
        <ul className="drift-list">
          {drift.items.map((item, index) => (
            <li key={`${item.code}:${index}`} className={item.material ? 'material' : undefined}>
              <span className="visually-hidden">
                {item.material ? 'Material change: ' : 'For information: '}
              </span>
              <DriftItem
                item={item}
                drift={drift}
                workspaceId={task.workspace_id}
                onArtifact={onArtifact}
              />
            </li>
          ))}
          {drift.omitted_items > 0 && <li>{plural(drift.omitted_items, 'more change')}.</li>}
        </ul>
      )}
      {published && (
        <p className="drift-published">
          {published.material
            ? `When this result was published, its inputs had already changed (c${published.basis.sequence} → c${published.current.sequence}).`
            : 'Nothing material had changed when this result was published.'}
        </p>
      )}
      {onRerun && drift.material && (
        <Button variant="secondary" icon={RefreshCw} onClick={onRerun}>
          Re-run on c{drift.current.sequence}
        </Button>
      )}
    </section>
  )
}
