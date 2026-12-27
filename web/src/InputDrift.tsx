import { Link } from 'react-router-dom'
import { GitCompareArrows, RefreshCw } from 'lucide-react'
import { Button } from './components'
import type { InputDrift, InputDriftItem, Task } from './types'

const reviewLabel = (status?: string | null) => (status ?? 'unreviewed').replaceAll('_', ' ')

function plural(count: number, noun: string) {
  return `${count} ${noun}${count === 1 ? '' : 's'}`
}

function countsLabel(counts: InputDrift['counts']) {
  return Object.entries(counts)
    .filter(([code]) => code !== 'checkpoint_advanced')
    .map(([code, count]) => `${code.replaceAll('_', ' ')} ×${count}`)
    .join(', ')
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
          {plural(item.checkpoints ?? 0, 'checkpoint')} published since this task was frozen
          {item.file_inputs && !item.inputs_affected
            ? `; its files are unchanged in c${drift.current.sequence}`
            : ''}
          .
          {!!item.added_paths?.length && (
            <>
              {' '}
              New since then:{' '}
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
          <code>{item.path}</code> differs in c{drift.current.sequence}.{' '}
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
      return (
        <>
          <code>{item.path}</code> was deleted in c{item.deleted_in_sequence}.
        </>
      )
    case 'input_not_selected':
      return (
        <>
          <code>{item.path}</code> is not selected in c{drift.current.sequence}. It was not deleted.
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
          {item.in_effect_id && item.in_effect_id !== item.decision_id
            ? `, since replaced by “${item.in_effect_title}”`
            : ''}
          {item.accepts_checkpoint ? '. It accepts that checkpoint' : ''}.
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
          now {reviewLabel(item.current_review_status)}. It was{' '}
          {reviewLabel(item.frozen_review_status)}.
        </>
      )
    case 'objection_disputed':
      return (
        <>
          Objection <code>{item.objection_id}</code>
          {item.severity ? ` (${item.severity})` : ''} on source result{' '}
          <Link to={`/explorations/${workspaceId}?task=${item.task_id}`}>
            “{item.title || item.task_id?.slice(0, 8)}”
          </Link>{' '}
          received {plural(item.disputes ?? 1, 'new disagreement')}
          {item.status ? ` on its ${item.status} disposition` : ''} after this task was frozen.
        </>
      )
    case 'research_publication_superseded':
      return (
        <>
          Research {item.kind?.replaceAll('_', ' ') ?? 'publication'}{' '}
          {item.current_id ? (
            <Link to={`/explorations/${workspaceId}?tab=research&research=${item.current_id}`}>
              “{item.title || item.key}”
            </Link>
          ) : (
            <>“{item.title || item.key}”</>
          )}
          {item.key ? (
            <>
              {' '}
              (<code>{item.key}</code>)
            </>
          ) : null}{' '}
          advanced from v{item.frozen_version} to v{item.current_version}.
        </>
      )
    case 'research_annotation_added':
      return (
        <>
          Figure{' '}
          {item.figure_id ? (
            <Link to={`/explorations/${workspaceId}?tab=research&research=${item.figure_id}`}>
              “{item.title || item.key || item.figure_id.slice(0, 8)}”
            </Link>
          ) : (
            <>“{item.title || item.key}”</>
          )}
          {item.version != null ? ` (v${item.version})` : ''} received{' '}
          {plural(item.annotations ?? 1, 'new annotation')} after this task was frozen.
        </>
      )
  }
}

function DriftGroup({
  title,
  items,
  task,
  onArtifact,
}: {
  title: string
  items: InputDriftItem[]
  task: Task
  onArtifact: (id: string) => void
}) {
  if (!items.length) return null
  return (
    <div className="drift-group">
      <h4>{title}</h4>
      <ul className="drift-list">
        {items.map((item, index) => (
          <li key={`${item.code}:${index}`}>
            <DriftItem
              item={item}
              drift={task.input_drift}
              workspaceId={task.workspace_id}
              onArtifact={onArtifact}
            />
          </li>
        ))}
      </ul>
    </div>
  )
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
  const frozenCurrent = drift.frozen_current?.sequence ?? drift.basis.sequence
  return (
    <section className={`drift-panel${drift.material ? ' material' : ''}`} aria-label="Input drift">
      <h3>
        <GitCompareArrows size={16} aria-hidden="true" />
        {drift.material
          ? 'Inputs changed after this task was frozen.'
          : drift.items.length
            ? 'Newer shared state. Nothing material for this task.'
            : 'No current input drift.'}
      </h3>
      <p>
        Its inputs stay fixed to c{drift.basis.sequence}
        {frozenCurrent !== drift.basis.sequence
          ? `, chosen while c${frozenCurrent} was current`
          : ''}
        {drift.current.sequence !== null && drift.current.sequence !== frozenCurrent
          ? `. The current checkpoint is c${drift.current.sequence}`
          : ''}
        . Drift informs review. It never changes this task or its result.
      </p>
      <DriftGroup
        title="Material changes"
        items={drift.items.filter((item) => item.material)}
        task={task}
        onArtifact={onArtifact}
      />
      <DriftGroup
        title="For context"
        items={drift.items.filter((item) => !item.material)}
        task={task}
        onArtifact={onArtifact}
      />
      {drift.omitted_items > 0 && (
        <p>Not listed here: {plural(drift.omitted_items, 'more change')}.</p>
      )}
      {published && (
        <p className="drift-published">
          {published.material
            ? `When this result was published, its inputs had already drifted: ${countsLabel(published.counts)}.`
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
